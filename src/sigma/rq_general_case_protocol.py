"""Pure case/order binding for bounded empirical protocols.

This module never registers, claims, or dispatches an arm. Digests are
commitments supplied by an independent custodian, not custody authentication.
The live registry owner must separately enforce actual consent and resources.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from math import isfinite, sqrt
from pathlib import Path
from statistics import mean, stdev
from typing import Any

from sigma import rq_benchmarks as rq
from sigma.rq_architecture_profiles import profiles
from sigma.rq_case_adjudication import freeze_case
from sigma.rq_matched_runs import expected_verification_versions
from sigma.rq_trial_order import freeze_onp_order, freeze_sealed_order, freeze_trial_order

VERSION = "rq-general-case-protocol-v1"
_STAGES = ("pre_stagnation", "blocked")
_CATEGORIES = ("onp", "mathematical", "computational", "evidence-limited")
_COMMITMENTS = (
    "starting_state_sha256",
    "access_sha256",
    "source_snapshot_sha256",
    "custody_commitment_sha256",
)


def _digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


def freeze_case_protocol(
    phase: str,
    cases: dict[str, dict[str, Any]],
    *,
    snapshots: dict[str, str] | None = None,
    reviewer_seed: int,
) -> dict[str, Any]:
    """Bind the existing predeclared order to independently frozen case criteria."""
    if phase not in (
        "historical_calibration",
        "historical_exploratory",
        "sealed_pilot",
        "sealed_calibration",
        "sealed_ablation",
        "sealed_replication",
    ):
        raise ValueError("Unsupported general-case phase")
    historical = phase.startswith("historical_")
    keys = _STAGES if historical else _CATEGORIES
    if (
        not isinstance(cases, dict)
        or set(cases) != set(keys)
        or type(reviewer_seed) is not int
        or (historical and not isinstance(snapshots, dict))
        or (not historical and snapshots is not None)
    ):
        raise ValueError("Invalid case protocol inventory")
    case_ids: set[str] = set()
    case_digests: set[str] = set()
    starting_digests: set[str] = set()
    bindings: dict[str, dict[str, str]] = {}
    for key in keys:
        case = cases[key]
        if not isinstance(case, dict):
            raise TypeError("Invalid case definition")
        rebuilt = freeze_case({k: v for k, v in case.items() if k != "sha256"})
        if (
            rebuilt != case
            or case["category"] != ("onp" if historical else key)
            or case["partition"] != ("historical_exploratory" if historical else "sealed_candidate")
            or case["case_id"] in case_ids
            or case["sha256"] in case_digests
            or case["starting_state_sha256"] in starting_digests
        ):
            raise ValueError("Changed, reused or ineligible case")
        case_ids.add(case["case_id"])
        case_digests.add(case["sha256"])
        starting_digests.add(case["starting_state_sha256"])
        bindings[key] = {
            "case_sha256": case["sha256"],
            **{field: case[field] for field in _COMMITMENTS},
        }
    if historical:
        assert snapshots is not None
        order = freeze_onp_order(phase.removeprefix("historical_"), snapshots)
    elif phase == "sealed_pilot":
        order = freeze_trial_order("pilot", {key: cases[key]["sha256"] for key in keys})
    else:
        order = freeze_sealed_order(phase, {key: cases[key]["sha256"] for key in keys})
    arm_names = {arm for block in order["blocks"] for arm in block["arms"]}
    paired_names = sorted(arm_names - {"unaided_single_model"})
    versions = expected_verification_versions(paired_names)
    slots: list[dict[str, Any]] = []
    for block in order["blocks"]:
        key = block["stage"] if historical else block["case_category"]
        for arm in block["arms"]:
            slot: dict[str, Any] = {
                "phase": phase,
                "case_key": key,
                "block": block["block"],
                "arm": arm,
                "order_sha256": order["sha256"],
                **bindings[key],
                "profile_environment": (
                    profiles()[arm].experiment_environment() if arm in paired_names else None
                ),
                "verification_dependency_version": versions.get(arm),
            }
            if historical:
                slot["snapshot_sha256"] = block["snapshot_sha256"]
            if "contrast" in block:
                slot["contrast"] = block["contrast"]
            slots.append({**slot, "slot_id": rq.freeze(slot)})
    body = {
        "version": VERSION,
        "phase": phase,
        "reviewer_seed": reviewer_seed,
        "order": order,
        "bindings": bindings,
        "slots": slots,
        "custody_authenticated": False,
        "production_launch_authorized": False,
        "confirmatory_eligible": False,
    }
    return {**body, "sha256": rq.freeze(body)}


def validate_case_slot(
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    *,
    phase: str,
    cases: dict[str, dict[str, Any]],
    snapshots: dict[str, str] | None,
    reviewer_seed: int,
    slot_id: str,
    observed_commitments: dict[str, str],
) -> dict[str, Any]:
    """Rebuild the whole case/phase roster and bind a single exact slot."""
    rebuilt = freeze_case_protocol(phase, cases, snapshots=snapshots, reviewer_seed=reviewer_seed)
    if rebuilt != protocol or rebuilt["sha256"] != expected_protocol_sha256:
        raise ValueError("Changed or unregistered case protocol")
    selected = [slot for slot in rebuilt["slots"] if slot["slot_id"] == slot_id]
    if len(selected) != 1:
        raise ValueError("Unknown or duplicate case slot")
    slot = selected[0]
    keys = ("case_sha256", *_COMMITMENTS)
    if phase.startswith("historical_"):
        keys = (*keys, "snapshot_sha256")
    if observed_commitments != {key: slot[key] for key in keys}:
        raise ValueError("Observed case commitments differ from registered slot")
    return deepcopy(slot)


def validate_case_consent(
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    *,
    consent: dict[str, Any] | None,
    expected_authorization_sha256: str,
    expected_campaign_sha256: str,
) -> None:
    """Check an exact separate live declaration; not a registration or grant.

    Call validate_case_slot as well, using independently retained case inputs.
    RED owns verification of actual authorization, credential, physical slot
    and campaign claim. A supplied digest alone does not authenticate consent.
    """
    if (
        not all(
            _digest(value)
            for value in (
                expected_protocol_sha256,
                expected_authorization_sha256,
                expected_campaign_sha256,
            )
        )
        or not isinstance(protocol, dict)
        or protocol.get("version") != VERSION
        or protocol.get("sha256") != expected_protocol_sha256
        or rq.freeze({k: v for k, v in protocol.items() if k != "sha256"})
        != expected_protocol_sha256
        or consent
        != {
            "mode": "bounded_live",
            "case_protocol_sha256": expected_protocol_sha256,
            "authorization_sha256": expected_authorization_sha256,
            "campaign_sha256": expected_campaign_sha256,
        }
    ):
        raise ValueError("Missing or changed independent bounded-live declaration")


def summarize_case_observations(
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    *,
    phase: str,
    cases: dict[str, dict[str, Any]],
    snapshots: dict[str, str] | None,
    reviewer_seed: int,
    observations: list[dict[str, Any]],
) -> dict[str, Any]:
    """Descriptive analysis of already adjudicated observations, not an evaluator.

    Independent report hashes and counts are declarations supplied by the
    caller. This does not verify reviews, custody, receipts, or eligibility.
    Missing observations never become zero. No general-case primary rate is
    synthesized from incomplete accounting or declared denominators.
    """
    rebuilt = freeze_case_protocol(phase, cases, snapshots=snapshots, reviewer_seed=reviewer_seed)
    if rebuilt != protocol or rebuilt["sha256"] != expected_protocol_sha256:
        raise ValueError("Changed or unregistered analysis protocol")
    slots = {slot["slot_id"]: slot for slot in rebuilt["slots"]}
    observed: dict[str, dict[str, Any]] = {}
    evidence: set[str] = set()
    for row in observations:
        if not isinstance(row, dict):
            raise TypeError("Invalid case observation")
        if set(row) != {
            "slot_id",
            "report_sha256",
            "advance_count",
            "full_success",
            "validity_regression",
        }:
            raise ValueError("Invalid case observation")
        slot_id = row["slot_id"]
        count = row["advance_count"]
        if (
            not isinstance(slot_id, str)
            or slot_id not in slots
            or slot_id in observed
            or not _digest(row["report_sha256"])
            or row["report_sha256"] in evidence
            or (count is not None and (type(count) is not int or count < 0))
            or (count is not None and count > len(cases[slots[slot_id]["case_key"]]["advances"]))
            or any(
                row[key] is not None and type(row[key]) is not bool
                for key in ("full_success", "validity_regression")
            )
            or (row["full_success"] is True and (count is None or count == 0))
        ):
            raise ValueError("Unknown, duplicated or invalid case observation")
        observed[slot_id] = row
        evidence.add(row["report_sha256"])

    by_pair: dict[tuple[str, str, int], dict[str, dict[str, Any]]] = {}
    for slot in slots.values():
        contrast = slot.get("contrast", phase)
        key = (contrast, slot["case_key"], slot["block"])
        by_pair.setdefault(key, {})[slot["arm"]] = observed.get(slot["slot_id"], {})
    calibration = phase.endswith("calibration")
    summaries: list[dict[str, Any]] = []
    for contrast in sorted({key[0] for key in by_pair}):
        by_case: dict[str, list[float]] = {}
        calibration_cases: list[dict[str, str]] = []
        complete_pairs = 0
        planned_pairs = 0
        regression = False
        unknown_validity = False
        for case_key in cases:
            pairs = [
                pair
                for (name, key, _), pair in by_pair.items()
                if name == contrast and key == case_key
            ]
            planned_pairs += len(pairs)
            control = "iteration" if contrast == "scheduler" else "paired_control"
            left = [pair[control] for pair in pairs]
            right = [next(row for arm, row in pair.items() if arm != control) for pair in pairs]
            all_rows = left + right
            known = all(row.get("advance_count") is not None for row in all_rows)
            regression = regression or any(row.get("validity_regression") is True for row in right)
            unknown_validity = unknown_validity or any(
                row.get("validity_regression") is None for row in all_rows
            )
            if calibration:
                complete = known and all(
                    row.get("full_success") is not None
                    and row.get("validity_regression") is not None
                    for row in all_rows
                )
                if not complete:
                    status = "inconclusive"
                elif any(row["validity_regression"] for row in all_rows):
                    status = "inconclusive_validity_regression"
                elif all(row["full_success"] for row in left) or all(
                    row["full_success"] for row in right
                ):
                    status = "ceiling"
                elif all(row["advance_count"] == 0 for row in all_rows):
                    status = "floor"
                else:
                    status = "informative_screen_only"
                calibration_cases.append({"case_key": case_key, "screen": status})
            for lrow, rrow in zip(left, right, strict=True):
                lcount, rcount = lrow.get("advance_count"), rrow.get("advance_count")
                if lcount is not None and rcount is not None:
                    by_case.setdefault(case_key, []).append(float(rcount - lcount))
                    complete_pairs += 1
        cluster_means = {key: mean(values) for key, values in by_case.items()}
        values = list(cluster_means.values())
        full = complete_pairs == planned_pairs
        if regression:
            disposition = "disable_or_tune_pending_review"
        elif not full or unknown_validity:
            disposition = "inconclusive_missing_evidence"
        else:
            # Absolute advance counts alone cannot establish the joint token,
            # cost, validity and uncertainty criteria of the original protocol.
            disposition = "inconclusive_primary_rates_unverified"
        summaries.append(
            {
                "contrast": contrast,
                "planned_pairs": planned_pairs,
                "complete_pairs": complete_pairs,
                "case_mean_deltas": cluster_means,
                "mean_case_delta": mean(values) if values else None,
                "case_delta_sample_stddev": stdev(values) if len(values) > 1 else None,
                "leave_one_case_out": {
                    key: mean(value for name, value in cluster_means.items() if name != key)
                    for key in cluster_means
                    if len(cluster_means) > 1
                },
                "calibration_screens": calibration_cases,
                "consequential_validity_regression_reported": regression,
                "all_validity_observations_present": not unknown_validity,
                "disposition": disposition,
            }
        )
    return {
        "protocol_sha256": expected_protocol_sha256,
        "planned_slots": len(slots),
        "observed_slots": len(observed),
        "missing_slots": len(slots) - len(observed),
        "comparisons": summaries,
        "practical_absolute_delta": 0.25,
        "practical_token_and_cost_relative_delta": 0.10,
        "primary_rates_verified": False,
        "custody_authenticated": False,
        "confirmatory_eligible": False,
    }


def summarize_reconciled_rates(
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    *,
    phase: str,
    cases: dict[str, dict[str, Any]],
    snapshots: dict[str, str] | None,
    reviewer_seed: int,
    observations: list[dict[str, Any]],
    accounting_by_slot: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Numerical consumer of adjudicated counts and reconciled resource totals.

    The actual live review/terminal/receipt validators must supply inputs.
    This function alone cannot authenticate their origin and deliberately never
    declares primary rates verified or a treatment retained. It reports
    conditional descriptive rates only, suppressing all incomplete pairs.
    """
    report = summarize_case_observations(
        protocol,
        expected_protocol_sha256,
        phase=phase,
        cases=cases,
        snapshots=snapshots,
        reviewer_seed=reviewer_seed,
        observations=observations,
    )
    slots = {slot["slot_id"]: slot for slot in protocol["slots"]}
    observed = {row["slot_id"]: row for row in observations}
    if not set(accounting_by_slot) <= set(slots):
        raise ValueError("Unknown accounting slot")
    pairs: dict[tuple[str, str, int], dict[str, dict[str, Any]]] = {}
    missing_rates = []
    rate_rows = []
    for slot_id, slot in slots.items():
        row = observed.get(slot_id, {})
        count = row.get("advance_count")
        accounting = accounting_by_slot.get(slot_id)
        tokens = accounting.get("reported_tokens") if accounting is not None else None
        cost = accounting.get("equivalent_cost_usd") if accounting is not None else None
        if tokens is not None and (type(tokens) is not int or tokens < 0):
            raise ValueError("Invalid reconciled token denominator")
        if cost is not None and (type(cost) not in (int, float) or not isfinite(cost) or cost < 0):
            raise ValueError("Invalid reconciled cost denominator")
        complete = (
            accounting is not None
            and accounting.get("budget_exceeded") is False
            and accounting.get("missing_settled_receipts") == 0
            and accounting.get("unknown_or_reserved_calls") == 0
            and accounting.get("rejected_calls") == 0
            and count is not None
            and row.get("validity_regression") is not None
            and tokens is not None
            and tokens > 0
            and cost is not None
            and cost > 0
        )
        rates: dict[str, Any] = {
            "slot_id": slot_id,
            "advance_count": None,
            "per_million_tokens": None,
            "per_equivalent_dollar": None,
        }
        if complete and count is not None and tokens is not None and cost is not None:
            rates.update(
                advance_count=count,
                per_million_tokens=count * 1_000_000 / tokens,
                per_equivalent_dollar=count / cost,
            )
        if not complete:
            missing_rates.append(slot_id)
        rate_rows.append(rates)
        key = (slot.get("contrast", phase), slot["case_key"], slot["block"])
        pairs.setdefault(key, {})[slot["arm"]] = rates
    comparisons = []
    for contrast in sorted({key[0] for key in pairs}):
        rows = [(key[1], pair) for key, pair in pairs.items() if key[0] == contrast]
        control = "iteration" if contrast == "scheduler" else "paired_control"
        metrics = {}
        for metric in ("advance_count", "per_million_tokens", "per_equivalent_dollar"):
            case_deltas: dict[str, list[float]] = {}
            case_relative: dict[str, list[float]] = {}
            complete_count = 0
            for case_key, pair in rows:
                left = pair[control][metric]
                right = next(value[metric] for arm, value in pair.items() if arm != control)
                if left is None or right is None:
                    continue
                complete_count += 1
                case_deltas.setdefault(case_key, []).append(right - left)
                if left > 0:
                    case_relative.setdefault(case_key, []).append((right - left) / left)
            values = {key: mean(deltas) for key, deltas in case_deltas.items()}
            cluster_values = list(values.values())
            all_pairs = complete_count == len(rows)
            relative_values = {
                key: mean(deltas)
                for key, deltas in case_relative.items()
                if len(deltas) == len(case_deltas[key])
            }
            # Small-cluster t interval is descriptive, not evidence of
            # confirmatory eligibility or independent case sampling.
            n = len(cluster_values)
            estimate = mean(cluster_values) if n else None
            deviation = stdev(cluster_values) if n > 1 else None
            critical = {2: 12.706, 3: 4.303, 4: 3.182}.get(n)
            half_width = (
                critical * deviation / sqrt(n)
                if all_pairs and critical is not None and deviation is not None
                else None
            )
            metrics[metric] = {
                "planned_pairs": len(rows),
                "complete_pairs": complete_count,
                "case_mean_deltas": values,
                "mean_delta": estimate,
                "sample_stddev": deviation,
                "descriptive_t_interval_95": (
                    [estimate - half_width, estimate + half_width]
                    if estimate is not None and half_width is not None
                    else None
                ),
                "mean_relative_delta": (
                    mean(relative_values.values())
                    if all_pairs and len(relative_values) == len(cases)
                    else None
                ),
                "leave_one_case_out": {
                    key: mean(value for name, value in values.items() if name != key)
                    for key in values
                    if len(values) > 1
                },
            }
        complete_pairs = all(
            metric["complete_pairs"] == metric["planned_pairs"] for metric in metrics.values()
        )
        scientific = next(row for row in report["comparisons"] if row["contrast"] == contrast)
        screen = _conditional_effect_screen(
            phase, metrics, complete_pairs=complete_pairs, scientific=scientific
        )
        comparisons.append(
            {
                "contrast": contrast,
                "metrics": metrics,
                "all_pairs_complete": complete_pairs,
                "conditional_effect_screen": screen,
            }
        )
    report["conditional_rate_rows"] = rate_rows
    report["conditional_rate_comparisons"] = comparisons
    report["missing_rate_slots"] = missing_rates
    report["primary_rates_verified"] = False
    report["qualification"] = (
        "Conditional descriptive analysis; actual independent scientific review, "
        "receipt custody and live terminal verification are separate gates."
    )
    return report


def _conditional_effect_screen(
    phase: str,
    metrics: dict[str, Any],
    *,
    complete_pairs: bool,
    scientific: dict[str, Any],
) -> str:
    """Apply preregistered falsification rules without granting eligibility."""
    if phase.endswith("calibration"):
        return "calibration_only_not_treatment_effect"
    if scientific["consequential_validity_regression_reported"]:
        return "adverse_validity_tune_or_disable_pending_review"
    if not complete_pairs or not scientific["all_validity_observations_present"]:
        return "inconclusive_missing_evidence"
    absolute = metrics["advance_count"]
    efficiency = (metrics["per_million_tokens"], metrics["per_equivalent_dollar"])
    # Zero baseline is not a relative gain. Report the absolute delta but
    # do not assert that the joint relative-efficiency gate was met.
    if any(metric["mean_relative_delta"] is None for metric in efficiency):
        return "inconclusive_relative_baseline_unavailable"
    intervals = [metric["descriptive_t_interval_95"] for metric in metrics.values()]
    if any(interval is None for interval in intervals):
        return "inconclusive_uncertainty_unavailable"
    if any(interval[1] <= 0 for interval in intervals):
        return "no_positive_effect_in_conditional_interval"
    if any(interval[0] <= 0 for interval in intervals):
        return "inconclusive_uncertainty_includes_no_benefit"
    if absolute["mean_delta"] < 0.25 or any(
        metric["mean_relative_delta"] < 0.10 for metric in efficiency
    ):
        return "conditional_practical_threshold_not_met"
    # The screen is descriptive; neither custody nor reviewer independence,
    # eligibility, nor provider receipt provenance follows from arithmetic.
    return "conditional_threshold_met_not_acceptance"


def read_reconciled_case_accounting(
    path: Path,
    plan: dict[str, Any],
    expected_campaign_sha256: str,
    slot_id: str,
    binding_sha256: str,
    ledger: dict[str, Any],
    receipts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Delegate to the public GREEN receipt validator; never mutate a journal."""
    from sigma.rq_campaign_budget import read_reconciled_slot

    return read_reconciled_slot(
        path, plan, expected_campaign_sha256, slot_id, binding_sha256, ledger, receipts
    )


def _elapsed_to_supported_finding(record: dict[str, Any], statuses: dict[str, str]) -> float | None:
    """Use only actual saved timestamps of independently adjudicated advances."""
    try:
        start = datetime.fromisoformat(record["started_at"])
        end = datetime.fromisoformat(record["updated_at"])
        if start.tzinfo is None or end.tzinfo is None or end < start:
            return None
        supported = {key for key, status in statuses.items() if status == "supported"}
        if not supported:
            return None
        times: dict[str, float] = {}
        for finding in record["artifacts"]:
            identifier = finding["id"]
            if identifier not in supported:
                continue
            committed = datetime.fromisoformat(finding["created_at"])
            if identifier in times or committed.tzinfo is None or not start <= committed <= end:
                return None
            times[identifier] = (committed - start).total_seconds()
        return min(times.values()) if set(times) == supported else None
    except (KeyError, TypeError, ValueError):
        return None


def _comparator_time_to_supported_advance(
    terminal: dict[str, Any], review: dict[str, Any]
) -> float | None:
    """A one-shot result has only a whole-response local elapsed time.

    Use RED's already validated, result-digest-bound local interval; do not
    infer a meaningful advance from a successful transport or provider clock.
    """
    elapsed = terminal["private_comparator_elapsed_seconds"]
    count = review["advance_count"]
    if (
        terminal["binding"]["review_eligible"] is True
        and review["validity_regression"] is False
        and review["adjudication"]["adjudication_complete"] is True
        and type(count) is int
        and count > 0
        and type(elapsed) in (int, float)
        and isfinite(elapsed)
        and elapsed >= 0
    ):
        return float(elapsed)
    return None


def paired_adjudication_diagnostics(
    case: dict[str, Any], record: dict[str, Any], bound_review: dict[str, Any]
) -> dict[str, Any]:
    """Reuse case adjudication, not a second evaluator.

    This helper consumes the independently validated review from the live
    packet binder. It does not authenticate the reviewer or packet itself.
    """
    from sigma.rq_case_adjudication import adjudicate

    adjudication = adjudicate(case, record, bound_review)
    return {
        "adjudication": adjudication,
        "time_to_first_supported_advance_seconds": (
            _elapsed_to_supported_finding(record, adjudication["status_by_finding"])
            if adjudication["adjudication_complete"]
            else None
        ),
        "review_identity_authenticated_here": False,
    }


def _resource_diagnostics(accounting: dict[str, Any]) -> dict[str, Any]:
    """Preserve known and held liabilities without normalizing missing usage."""
    fields = (
        "calls",
        "known_tokens",
        "known_equivalent_cost_usd",
        "held_tokens",
        "held_equivalent_cost_usd",
        "captured_http_responses",
        "settled_receipts",
        "missing_settled_receipts",
        "unknown_or_reserved_calls",
        "rejected_calls",
        "budget_exceeded",
        "reported_tokens",
        "equivalent_cost_usd",
    )
    return {
        **{key: accounting.get(key) for key in fields},
        "provider_invoice_verified": False,
    }


def _category_counts(counts: dict[str, int], allowed: set[str]) -> dict[str, int]:
    """Retain finite category counts, never arbitrary private text as a key."""
    result = {key: value for key, value in counts.items() if key in allowed}
    other = sum(value for key, value in counts.items() if key not in allowed)
    if other:
        result["other_or_unknown"] = other
    return result


def _retrieval_diagnostics(wire: dict[str, Any]) -> dict[str, Any]:
    """Preserve the producer's outcomes and distinguish unknown from zero."""
    known = _category_counts(
        wire["retrieval_outcome_occurrences"],
        {
            "delivered",
            "budget_or_size",
            "inaccessible",
            "uncertain_delivery",
            "transient_failure",
            "absent_or_inaccessible",
            "absent",
            "unavailable",
        },
    )
    complete = wire["retrieval_outcome_occurrences_complete"]
    return {
        "retrieval_outcome_count": sum(known.values()) if complete else None,
        "retrieval_outcome_occurrences": known if complete else None,
        "retrieval_outcome_count_known": sum(known.values()),
        "retrieval_outcome_occurrences_known": known,
        "retrieval_outcome_occurrences_complete": complete,
        "retrieval_context_attempts_observed": wire["retrieval_context_attempts_observed"],
        "role_context_attempts_parsed": wire["role_context_attempts_parsed"],
        "retrieval_qualification": wire["retrieval_qualification"],
    }


def _review_diagnostics(review: dict[str, Any]) -> dict[str, Any]:
    evaluation = review["evaluation"]
    dimensions = evaluation["dimensions"]
    return {
        "independently_assessed": evaluation["independently_assessed"],
        "unassessed_or_conflicting": evaluation["unassessed_or_conflicting"],
        "reviewed_kind_counts": _category_counts(dimensions["kind"], rq.KINDS),
        "reviewed_rigor_counts": _category_counts(dimensions["rigor"], rq.RIGOR),
        "reviewed_importance_counts": _category_counts(dimensions["importance"], rq.IMPORTANCE),
        "reviewed_alignment_counts": _category_counts(dimensions["alignment"], rq.ALIGNMENT),
        "assessment_complete": evaluation["assessment_complete"],
        # Unsupported is not necessarily an incorrect result; a correction is
        # not necessarily an independently supported negative result.
        "independently_verified_incorrect_conclusions": None,
        "independently_verified_useful_negative_results": None,
        "semantic_method_diversity": None,
        "prematurely_discarded_productive_directions": None,
    }


def _review_overhead(assigned: dict[str, Any], reviews: dict[str, Any]) -> dict[str, Any]:
    """Account each actual validated review once; do not price human labor."""
    complete = set(assigned) == set(reviews)
    accounts = [row["review_accounting"] for row in reviews.values()]
    return {
        "allocated_review_slots": len(assigned),
        "bound_review_slots": len(accounts),
        "known_provider_tokens": sum(row["known_tokens"] for row in accounts),
        "known_provider_equivalent_cost_usd": round(
            sum(row["known_equivalent_cost_usd"] for row in accounts), 9
        ),
        "reported_provider_tokens": (
            sum(row["reported_tokens"] for row in accounts) if complete else None
        ),
        "provider_equivalent_cost_usd": (
            round(sum(row["equivalent_cost_usd"] for row in accounts), 9) if complete else None
        ),
        "human_labor_cost_usd": None,
        "human_review_elapsed_seconds": None,
    }


def read_live_slot_diagnostics(
    directory: Path,
    *,
    expected_result_sha256: str,
    expected_authorization_sha256: str,
    expected_campaign_sha256: str,
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    phase: str,
    cases: dict[str, dict[str, Any]],
    snapshots: dict[str, str] | None,
    reviewer_seed: int,
) -> dict[str, Any]:
    """Join actual terminal/receipt verification to a preregistered slot.

    No review is inferred from successful completion. A failed/unknown or
    unreviewed run never produces a scientific advance count. This private
    diagnostic returns no actual scientific text, identity, path or receipt.
    """
    from sigma.obligation_lifecycle import STATES
    from sigma.rq_live_calibration import bind_terminal_live_result
    from sigma.rq_matched_runs import _process_diagnostics, _wire_diagnostics

    rebuilt = freeze_case_protocol(phase, cases, snapshots=snapshots, reviewer_seed=reviewer_seed)
    if rebuilt != protocol or rebuilt["sha256"] != expected_protocol_sha256:
        raise ValueError("Changed diagnostic protocol")
    slots = [row for row in rebuilt["slots"] if row["slot_id"] == directory.name]
    if len(slots) != 1:
        raise ValueError("Unknown diagnostic slot")
    slot = slots[0]
    bound = bind_terminal_live_result(
        directory,
        expected_result_sha256=expected_result_sha256,
        expected_authorization_sha256=expected_authorization_sha256,
    )
    terminal = bound["binding"]
    if (
        terminal["version"] != "rq-live-terminal-review-input-v1"
        or terminal["slot_id"] != slot["slot_id"]
        or terminal["case_sha256"] != slot["case_sha256"]
        or terminal["campaign_sha256"] != expected_campaign_sha256
        or terminal["authorization_sha256"] != expected_authorization_sha256
        or terminal["result_sha256"] != expected_result_sha256
        or terminal["scientific_result_accepted"] is not False
    ):
        raise ValueError("Terminal evidence differs from frozen diagnostic slot")
    record = bound["private_output"]
    process: dict[str, Any] | None = None
    wire: dict[str, Any] | None = None
    overhead: dict[str, Any] | None = None
    if slot["arm"] != "unaided_single_model" and isinstance(record, dict):
        process_full = _process_diagnostics(record)
        process = {
            "repeated_reported_blocked_or_stalled": process_full[
                "repeated_reported_blocked_or_stalled"
            ],
            "distinct_exact_method_texts": process_full["distinct_exact_method_texts"],
            "coordinator_decision_count": sum(process_full["coordinator_decisions"].values()),
            "scheduler_state_count": sum(process_full["saved_scheduler_states"].values()),
            "reported_opportunity_count": sum(process_full["selected_opportunity_modes"].values()),
            "starting_obligation_scientific_status": _category_counts(
                process_full["starting_obligation_scientific_status"], set(STATES)
            ),
            "reported_attempt_outcomes": _category_counts(
                process_full["skeptic_reported_outcomes"],
                {"blocked", "stalled", "progress", "completed", "failed", "unknown"},
            ),
            "selected_opportunity_modes": _category_counts(
                process_full["selected_opportunity_modes"],
                {"deepen", "discriminate", "challenge", "acquire", "reframe", "integrate", "defer"},
            ),
            "qualification": process_full["qualification"],
        }
        ledger = record["hard_budget_ledger"]
        wire_full = _wire_diagnostics(record, ledger["output_tokens_per_call"])
        # Attention is an observed wire projection, not scientific disposition.
        for key in (
            "attention_projection_counts",
            "attention_projection_counts_known",
            "attention_projection_attempts_observed",
            "attention_projection_qualification",
        ):
            process[key] = wire_full[key]
        # Drop raw per-call identities and text; preserve numerical/aggregate
        # diagnostic evidence without exposing the private output.
        wire = {
            "all_dispatch_caps_observed": wire_full["all_dispatch_caps_observed"],
            "role_context_bytes": wire_full["role_context_bytes"],
            "role_context_bytes_known": wire_full["role_context_bytes_known"],
            "role_context_attempts_observed": wire_full["role_context_attempts_observed"],
            **_retrieval_diagnostics(wire_full),
            "unverified_dispatch_count": len(wire_full["unverified_dispatch_output_cap_ids"]),
            "dispatch_overrun_count": len(wire_full["dispatch_caps_above_reservation"]),
        }
        overhead = {}
        for row in ledger["calls"]:
            purpose = row.get("purpose")
            if purpose not in {"role", "supervisor", "obligation_curation"}:
                purpose = "unknown"
            group = overhead.setdefault(
                purpose,
                {
                    "calls": 0,
                    "known_tokens": 0,
                    "known_equivalent_cost_usd": 0.0,
                    "unknown_or_reserved_calls": 0,
                    "rejected_calls": 0,
                },
            )
            group["calls"] += 1
            if row["status"] == "settled":
                group["known_tokens"] += row["input_tokens"] + row["output_tokens"]
                group["known_equivalent_cost_usd"] = round(
                    group["known_equivalent_cost_usd"] + row["cost_bound_usd"], 9
                )
            elif row["status"] == "rejected":
                group["rejected_calls"] += 1
            else:
                group["unknown_or_reserved_calls"] += 1
    # Transport completion is not an independently supported scientific advance.
    return {
        "slot_id": slot["slot_id"],
        "terminal_review_eligible": terminal["review_eligible"],
        "reported_tokens": terminal["accounting"]["reported_tokens"],
        "equivalent_cost_usd": terminal["accounting"]["equivalent_cost_usd"],
        "resource_accounting": _resource_diagnostics(terminal["accounting"]),
        "process_diagnostics": process,
        "wire_diagnostics": wire,
        "internal_overhead_by_purpose": overhead,
        "time_to_first_supported_advance_seconds": None,
        "independent_review_overhead_verified": False,
        "scientific_advance_count": None,
        "primary_rates_verified": False,
    }


def read_live_campaign_diagnostics(
    root: Path,
    *,
    expected_result_sha256_by_slot: dict[str, str],
    expected_authorization_sha256: str,
    expected_campaign_sha256: str,
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    phase: str,
    cases: dict[str, dict[str, Any]],
    snapshots: dict[str, str] | None,
    reviewer_seed: int,
) -> dict[str, Any]:
    """Read every planned slot; absence is explicit, changed evidence is rejected."""
    rebuilt = freeze_case_protocol(phase, cases, snapshots=snapshots, reviewer_seed=reviewer_seed)
    if rebuilt != protocol or rebuilt["sha256"] != expected_protocol_sha256:
        raise ValueError("Changed campaign diagnostic protocol")
    if (
        not root.is_absolute()
        or root.resolve() != root
        or not root.is_dir()
        or not _digest(expected_authorization_sha256)
        or not _digest(expected_campaign_sha256)
    ):
        raise ValueError("Invalid private campaign diagnostic root or commitment")
    slots = {row["slot_id"] for row in rebuilt["slots"]}
    if (
        not set(expected_result_sha256_by_slot) <= slots
        or any(not _digest(value) for value in expected_result_sha256_by_slot.values())
        or len(set(expected_result_sha256_by_slot.values())) != len(expected_result_sha256_by_slot)
    ):
        raise ValueError("Unknown or reused terminal result commitment")
    rows = []
    for slot in rebuilt["slots"]:
        identifier = slot["slot_id"]
        expected = expected_result_sha256_by_slot.get(identifier)
        diagnostic = (
            read_live_slot_diagnostics(
                root / identifier,
                expected_result_sha256=expected,
                expected_authorization_sha256=expected_authorization_sha256,
                expected_campaign_sha256=expected_campaign_sha256,
                protocol=protocol,
                expected_protocol_sha256=expected_protocol_sha256,
                phase=phase,
                cases=cases,
                snapshots=snapshots,
                reviewer_seed=reviewer_seed,
            )
            if expected is not None
            else None
        )
        rows.append(
            {
                "slot_id": identifier,
                "case_key": slot["case_key"],
                "block": slot["block"],
                "arm": slot["arm"],
                "contrast": slot.get("contrast", phase),
                "diagnostic": diagnostic,
                "status": "terminal_bound" if diagnostic is not None else "missing_or_unbound",
            }
        )
    return {
        "protocol_sha256": expected_protocol_sha256,
        "planned_slots": len(rows),
        "bound_slots": len(expected_result_sha256_by_slot),
        "missing_or_unbound_slots": len(rows) - len(expected_result_sha256_by_slot),
        "slots": rows,
        "independent_review_overhead_verified": False,
        "primary_rates_verified": False,
        "confirmatory_eligible": False,
    }


def read_live_scientific_report(
    root: Path,
    *,
    expected_authorization_sha256: str,
    expected_result_sha256_by_slot: dict[str, str],
    review_inputs_by_slot: dict[str, dict[str, dict[str, Any]]],
) -> dict[str, Any]:
    """Rebuild actual local terminal and settled review evidence, never dispatch.

    Each review reference contains only independently retained packet/review/
    attestation commitments and local filenames. Missing review, disagreement,
    or unresolved validity remains explicit. No caller-supplied scientific scores.
    """
    from sigma import rq_local_empirical as local
    from sigma.rq_campaign_budget import campaign_report
    from sigma.rq_live_calibration import bind_terminal_live_result
    from sigma.rq_live_review import read_live_review, review_agreement, validate_review_allocations

    manifest, artifacts = local.load_authorization(
        root,
        Path(__file__).resolve().parents[2],
        "authorization.json",
        expected_authorization_sha256,
    )
    local.validate_protocol(manifest, artifacts)
    protocol = artifacts["protocol"]
    assignments = validate_review_allocations(protocol, artifacts["review_plan"])
    if not set(review_inputs_by_slot) <= set(expected_result_sha256_by_slot):
        raise ValueError("Review without an independently retained terminal result")
    diagnostic = read_live_campaign_diagnostics(
        root,
        expected_result_sha256_by_slot=expected_result_sha256_by_slot,
        expected_authorization_sha256=expected_authorization_sha256,
        expected_campaign_sha256=manifest["campaign_sha256"],
        protocol=protocol,
        expected_protocol_sha256=manifest["protocol_sha256"],
        phase=protocol["phase"],
        cases=artifacts["cases"],
        snapshots=artifacts["snapshots"],
        reviewer_seed=protocol["reviewer_seed"],
    )
    observations = []
    accounts = {}
    review_hashes: set[str] = set()
    rows = []
    for slot in protocol["slots"]:
        identifier = slot["slot_id"]
        positions = review_inputs_by_slot.get(identifier, {})
        assigned = assignments[identifier]
        if not set(positions) <= set(assigned):
            raise ValueError("Unassigned reviewer position")
        reviews = {}
        for position, reference in positions.items():
            if set(reference) != {
                "independently_approved_packet_sha256",
                "review_name",
                "expected_review_sha256",
                "attestation_name",
                "expected_attestation_sha256",
            }:
                raise ValueError("Expected only private review artifact references")
            review = read_live_review(
                root / identifier,
                expected_result_sha256=expected_result_sha256_by_slot[identifier],
                expected_authorization_sha256=expected_authorization_sha256,
                position=position,
                **reference,
            )
            terminal = review["terminal_binding"]
            if (
                terminal["slot_id"] != identifier
                or terminal["case_sha256"] != slot["case_sha256"]
                or terminal["campaign_sha256"] != manifest["campaign_sha256"]
                or terminal["authorization_sha256"] != expected_authorization_sha256
                or terminal["result_sha256"] != expected_result_sha256_by_slot[identifier]
                or terminal["review_eligible"] is not True
                or review["case_sha256"] != slot["case_sha256"]
                or review["review_sha256"] in review_hashes
                or review["review_position"] != position
                or review["review_allocation_sha256"] != assigned[position]["binding_sha256"]
            ):
                raise ValueError("Review not bound to exact eligible terminal slot")
            review_hashes.add(review["review_sha256"])
            reviews[position] = review
        agreement = (
            review_agreement(reviews["primary"], reviews["secondary"])
            if set(reviews) == {"primary", "secondary"}
            else None
        )
        complete_positions = set(reviews) == set(assigned)
        primary = reviews.get("primary")
        usable = (
            primary is not None
            and complete_positions
            and (agreement is None or agreement["adjudication_required"] is False)
        )
        time_to_advance = None
        if usable and primary is not None:
            terminal = bind_terminal_live_result(
                root / identifier,
                expected_result_sha256=expected_result_sha256_by_slot[identifier],
                expected_authorization_sha256=expected_authorization_sha256,
            )
            if terminal["binding"] != primary["terminal_binding"]:
                raise ValueError("Reviewed terminal evidence changed")
            if terminal["binding"]["starting_state_sha256"] != slot["starting_state_sha256"]:
                raise ValueError("Reviewed logical starting state differs")
            science = primary["adjudication"]
            if (
                science["case_sha256"] != slot["case_sha256"]
                or science["distinct_expert_adjudicated_advances"] != primary["advance_count"]
                or science["adjudication_complete"] != (primary["advance_count"] is not None)
            ):
                raise ValueError("Review adjudication differs from bound observation")
            if slot["arm"] != "unaided_single_model":
                if primary["verified_review"] is None:
                    raise ValueError("Paired review lacks actual committed evidence")
                checked = paired_adjudication_diagnostics(
                    artifacts["cases"][slot["case_key"]],
                    terminal["private_output"],
                    primary["verified_review"],
                )
                if checked["adjudication"] != science:
                    raise ValueError("Changed paired adjudication")
                if primary["validity_regression"] is False:
                    time_to_advance = checked["time_to_first_supported_advance_seconds"]
            else:
                if primary["verified_review"] is not None:
                    raise ValueError("Unaided evidence cannot be represented as paired steps")
                time_to_advance = _comparator_time_to_supported_advance(terminal, primary)
            observations.append(
                {
                    "slot_id": identifier,
                    "report_sha256": primary["review_sha256"],
                    "advance_count": primary["advance_count"],
                    "full_success": primary["full_success"],
                    "validity_regression": primary["validity_regression"],
                }
            )
            accounts[identifier] = primary["terminal_binding"]["accounting"]
        rows.append(
            {
                "slot_id": identifier,
                "expected_review_count": len(assigned),
                "bound_review_count": len(reviews),
                "agreement": agreement,
                "complete_review_positions": complete_positions,
                "advance_count": primary["advance_count"] if usable and primary else None,
                "validity_regression": primary["validity_regression"]
                if usable and primary
                else None,
                "time_to_first_supported_advance_seconds": time_to_advance,
                "time_to_advance_basis": (
                    (
                        "local_dispatch_to_complete_response"
                        if slot["arm"] == "unaided_single_model"
                        else "saved_session_start_to_supported_finding"
                    )
                    if time_to_advance is not None
                    else None
                ),
                "review_metrics": _review_diagnostics(primary) if usable and primary else None,
                "review_overhead": _review_overhead(assigned, reviews),
                "full_success": primary["full_success"] if usable and primary else None,
                "reviewer_identity_authenticated_here": False,
                "human_review_fees_verified": False,
            }
        )
    comparison = summarize_reconciled_rates(
        protocol,
        manifest["protocol_sha256"],
        phase=protocol["phase"],
        cases=artifacts["cases"],
        snapshots=artifacts["snapshots"],
        reviewer_seed=protocol["reviewer_seed"],
        observations=observations,
        accounting_by_slot=accounts,
    )
    return {
        "version": "rq-live-scientific-report-v1",
        "protocol_sha256": manifest["protocol_sha256"],
        "terminal_diagnostics": diagnostic,
        "review_slots": rows,
        "campaign_accounting": campaign_report(
            root / "campaign-journal.json", artifacts["campaign"], manifest["campaign_sha256"]
        ),
        "conditional_comparison": comparison,
        "confounds": {
            "human_labor_cost_verified": False,
            "independent_custody_authenticated": False,
            "comparative_context_reduction_is_scientific_benefit": False,
            "unaided_dispatch_to_result_time_verified": False,
            "clock_qualification": (
                "Comparator time is local dispatch-to-complete-response; paired time is "
                "saved session start-to-supported-finding. Neither clock is independently "
                "authenticated. The intervals have different boundaries and must not be "
                "treated as identical end-to-end elapsed times."
            ),
            "qualification": (
                "Journal totals include closed slots; unclosed allocations remain held separately."
            ),
        },
        "primary_rates_verified": False,
        "independent_custody_authenticated_here": False,
        "confirmatory_eligible": False,
    }
