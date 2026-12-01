"""Pure case/order binding for bounded empirical protocols.

This module never registers, claims, or dispatches an arm. Digests are
commitments supplied by an independent custodian, not custody authentication.
The live registry owner must separately enforce actual consent and resources.
"""

from __future__ import annotations

from copy import deepcopy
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
                row.get("validity_regression") is None for row in right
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
