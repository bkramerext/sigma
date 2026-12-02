"""Private, passive comparison of actual saved research checkpoints.

No result here authorizes dispatch, closes an obligation, or establishes truth.
An earlier checkpoint must have been captured, not reconstructed from a final
session whose historical artifacts and settlement records may have changed.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from datetime import datetime
from typing import Any

from sigma import research_continuity, rq_benchmarks, session_observability

MAX_ROWS = 512
MAX_CHECKPOINT_BYTES = 16_000_000


def _rows(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError("Missing or malformed checkpoint inventory")
    if len(value) > MAX_ROWS:
        raise ValueError("Checkpoint inventory exceeds comparison limit")
    return value


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _id(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("Missing checkpoint identity")
    return hashlib.sha256(value.encode()).hexdigest()


def _time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Missing saved checkpoint timestamp")
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Checkpoint timestamp lacks time zone")
    return result


def _objective_coverage(
    record: dict[str, Any], entries: list[research_continuity.Entry]
) -> dict[str, Any]:
    desired = record.get("desired_outcomes")
    if not isinstance(desired, str) or not desired.strip():
        return {"status": "unavailable", "requirements": []}
    # Literal lines are display aids, not a newly invented scientific checklist.
    requirements = {line for line in desired.splitlines() if line.strip()}
    reported: set[str] = set()
    basis_recorded: set[str] = set()
    unmatched: set[str] = set()
    coverage = research_continuity.desired_outcome_coverage(entries, [record])
    reports = {
        row["source"]["artifact_id"]: row
        for version in coverage
        for row in version["reports"]
    }
    for _, artifact, _ in entries:
        review = _object(_object(artifact.get("skeptic_output")).get("scientific_evidence_review"))
        raw = review.get("objective_requirements", [])
        if not isinstance(raw, list):
            continue
        exact = {item for item in raw if isinstance(item, str) and item.strip()}
        matches = requirements if desired in exact else requirements & exact
        unmatched.update(exact - requirements - {desired})
        if not str(review.get("rationale") or "").strip():
            continue
        reported.update(matches)
        native = reports.get(artifact["id"], {})
        if (
            native.get("basis_state") == "basis_supplied_not_independently_inspected"
            and native.get("basis_current_applicability") == "unassessed"
            and review.get("sufficiency") == "sufficient_for_scoped_claim"
            and not artifact.get("retracted_by_artifact_ids")
            and not _object(artifact.get("skeptic_output")).get("objective_retracted")
        ):
            basis_recorded.update(matches)
    return {
        "status": "recorded_not_independently_verified",
        "requirements": [
            {
                "requirement_sha256": _id(item),
                "assessment_reported": item in reported,
                "sufficient_basis_reported": item in basis_recorded,
            }
            for item in sorted(requirements)
        ],
        "unmatched_review_requirements": len(unmatched),
        "retained_reports_omitted": sum(row["reports_omitted"] for row in coverage),
        "qualification": "Literal desired-outcome lines only; no semantic coverage or scientific closure.",
    }


def _attempt_inventory(
    record: dict[str, Any], economics: dict[str, Any]
) -> tuple[list[dict[str, Any]], bool]:
    source = _rows(economics.get("attempts"))
    attempts = []
    identifiers = set()
    complete = _object(economics.get("session")).get("inventory_complete") is True
    for row in source:
        identifier = row.get("attempt_id")
        if not isinstance(identifier, str) or not identifier:
            complete = False
            continue
        key = _id(identifier)
        if key in identifiers:
            complete = False
            continue
        identifiers.add(key)
        attempts.append(
            {
                "attempt_sha256": key,
                "input_tokens": row.get("input_tokens"),
                "output_tokens": row.get("output_tokens"),
                "api_rate_equivalent_usd": row.get("api_rate_equivalent_usd"),
                "receipt": row.get("receipt"),
            }
        )
    # Legacy economics excludes curation; don't silently treat that inventory
    # as complete. Use the canonical auxiliary-aware reconciliation to detect it.
    native, gap = session_observability.attempts(record, include_auxiliary=True)
    complete = (
        complete
        and session_observability.inventory_complete(
            record, native, gap, include_auxiliary=True
        )
        and sum(row.get("attempt_status") != "not_dispatched" for row in native)
        == len(attempts)
    )
    return attempts, complete


def checkpoint(
    record: dict[str, Any], economics: dict[str, Any]
) -> dict[str, Any]:
    """Project a captured record and its native economics; aggregate only."""
    from sigma import research_slot_progress, research_state

    try:
        project, session = _id(record.get("project_id")), _id(record.get("id"))
        saved_at = _time(record.get("updated_at")).isoformat()
        artifacts = _rows(record.get("artifacts"))
        _rows(record.get("steps"))
        if len(rq_benchmarks.freeze(record)) != 64:
            raise ValueError("Invalid checkpoint digest")
        ids = {_id(row.get("id")) for row in artifacts}
        if len(ids) != len(artifacts) or any(
            row.get("project_id") != record["project_id"]
            or row.get("session_id") != record["id"]
            or not isinstance(row.get("strategy_id"), str)
            or type(row.get("sequence")) is not int
            for row in artifacts
        ):
            raise ValueError("Conflicting or incomplete artifact identity")
        entries: list[research_continuity.Entry] = [
            (
                record,
                row,
                {
                    "project_id": record["project_id"],
                    "session_id": record["id"],
                    "strategy_id": row["strategy_id"],
                    "artifact_id": row["id"],
                    "artifact_sequence": row["sequence"],
                },
            )
            for row in sorted(artifacts, key=lambda item: item["sequence"])
        ]
        explicit_changes = []
        if any(row.get("finding_relations") for row in artifacts):
            explicit_changes = research_state.build_current_understanding(
                record["project_id"], [record]
            )["changes"]
        changes = research_continuity.recorded_changes(
            entries, explicit_changes=explicit_changes
        )
        kinds = {
            row["source"]["artifact_id"]: row["kind"] for row in changes
        }
        findings = [
            {
                "finding_sha256": _id(row["id"]),
                "kind": kinds[row["id"]],
                "negative_result_reported": (
                    row.get("coordinator_decision") == "stop_decisive_counterexample"
                    or _object(row.get("skeptic_output")).get("stop_reason")
                    == "decisive_counterexample"
                ),
            }
            for row in artifacts
        ]
        attempts, complete = _attempt_inventory(record, economics)
        # Reuse the existing independent rubric's exact output binding, not a
        # self-score or an independently invented evaluation contract.
        output = rq_benchmarks.replay_output(
            {**record, "outcome": {"metrics": {"economics": economics}}}
        )
        latest: dict[str, dict[str, Any]] = {}
        for _, row, _ in entries:
            latest[row["strategy_id"]] = dict(row)
        material = set()
        for row in latest.values():
            impacts = _object(row.get("scientific_objective_review")).get(
                "obligation_impacts", []
            )
            if isinstance(impacts, list):
                for impact in impacts:
                    if (
                        isinstance(impact, dict)
                        and isinstance(impact.get("text"), str)
                        and impact.get("impact") != "nonblocking_followup"
                    ):
                        material.add(
                            rq_benchmarks.freeze(
                                {"strategy": row["strategy_id"], "text": impact["text"]}
                            )
                        )
        return {
            "version": 1,
            "status": "recorded",
            "project_sha256": project,
            "session_sha256": session,
            "saved_at": saved_at,
            "objective_sha256": rq_benchmarks.freeze(
                {"problem": record.get("problem"), "desired": record.get("desired_outcomes")}
            ),
            "reviewed_output_sha256": rq_benchmarks.freeze(output),
            "objective_coverage": _objective_coverage(record, entries),
            "findings": findings,
            "material_prerequisites_reported": sorted(material),
            "material_prerequisites_scope": "latest_saved_strategy_reviews_not_complete_ledger",
            "attempts": attempts,
            "attempt_inventory_complete": complete,
            "slot_progress": research_slot_progress.project(record),
            "execution_settings": session_observability.execution_settings(record),
            "independent_advancement": None,
        }
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return {"version": 1, "status": "unavailable", "reason": "checkpoint_incomplete"}


def compare(
    earlier: dict[str, Any],
    later: dict[str, Any],
    *,
    independent_observation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare two actual saved private projections, never synthesize a past state."""
    from sigma.research_metrics import _summary

    if (
        earlier.get("version") != 1
        or later.get("version") != 1
        or earlier.get("status") != "recorded"
        or later.get("status") != "recorded"
        or any(
            not earlier.get(key) or earlier[key] != later.get(key)
            for key in ("project_sha256", "session_sha256", "objective_sha256")
        )
        or _time(earlier.get("saved_at")) >= _time(later.get("saved_at"))
    ):
        raise ValueError("Comparison requires chronological checkpoints of the same objective")
    before = {row["finding_sha256"] for row in _rows(earlier["findings"])}
    after = {row["finding_sha256"] for row in _rows(later["findings"])}
    if not before <= after:
        raise ValueError("Finding inventory is not longitudinally comparable")
    new = [row for row in later["findings"] if row["finding_sha256"] not in before]
    previous_attempts = {
        row["attempt_sha256"]: row for row in _rows(earlier["attempts"])
    }
    current_attempts = {
        row["attempt_sha256"]: row for row in _rows(later["attempts"])
    }
    added = [row for key, row in current_attempts.items() if key not in previous_attempts]
    previous_changed = sum(
        current_attempts.get(key) != row for key, row in previous_attempts.items()
    )
    complete = (
        earlier.get("attempt_inventory_complete") is True
        and later.get("attempt_inventory_complete") is True
        and not previous_changed
    )
    usage = _summary(
        [
            {**row, "cached_input_tokens": None, "reasoning_tokens": None}
            for row in added
        ],
        complete=complete,
    )
    first_coverage = {
        row["requirement_sha256"]: row
        for row in earlier["objective_coverage"]["requirements"]
    }
    last_coverage = {
        row["requirement_sha256"]: row
        for row in later["objective_coverage"]["requirements"]
    }
    if first_coverage.keys() != last_coverage.keys():
        raise ValueError("Objective requirement projection changed")
    earlier_material = set(earlier["material_prerequisites_reported"])
    later_material = set(later["material_prerequisites_reported"])
    independent = None
    if independent_observation is not None:
        verified = rq_benchmarks.validated_observation(independent_observation)
        if (
            verified is None
            or verified["reviewed_output_sha256"] != later["reviewed_output_sha256"]
        ):
            raise ValueError("Independent review does not bind to the later saved output")
        new_ids = {row["finding_sha256"] for row in new}
        selected = [
            row
            for row in verified["evaluation"]["evidence"]
            if _id(row["finding_id"]) in new_ids
        ]
        observed = {_id(row["finding_id"]) for row in selected}
        input_total = usage["input_tokens"]["total"]
        output_total = usage["output_tokens"]["total"]
        evaluation = rq_benchmarks.evaluate(
            selected,
            finding_ids={
                value for value in verified["output"]["finding_ids"] if _id(value) in new_ids
            },
            evidence_ids=set(verified["output"]["evidence_ids"]),
            total_tokens=(
                input_total + output_total
                if type(input_total) is int and type(output_total) is int
                else None
            ),
        )
        independent = {
            "assessed": len(observed),
            "unassessed": len(new_ids - observed),
            "material_supported_contributions": evaluation[
                "material_supported_objective_contributions"
            ],
            "contribution_kinds": evaluation["material_supported_contribution_kinds"],
            "contributions_per_100k_tokens": evaluation["contributions_per_100k_tokens"],
            "qualification": "Explicit independent reviewer attestation, not proof or authentication.",
        }
    return {
        "status": "recorded_checkpoint_comparison",
        "earlier_saved_at": earlier["saved_at"],
        "later_saved_at": later["saved_at"],
        "new_findings": len(new),
        "recorded_change_kinds": dict(Counter(row["kind"] for row in new)),
        "negative_results_reported": sum(row["negative_result_reported"] for row in new),
        "new_requirements_assessed": sum(
            row["assessment_reported"] and not first_coverage[key]["assessment_reported"]
            for key, row in last_coverage.items()
        ),
        "new_requirements_with_reported_sufficient_basis": sum(
            row["sufficient_basis_reported"]
            and not first_coverage[key]["sufficient_basis_reported"]
            for key, row in last_coverage.items()
        ),
        "requirements_losing_reported_sufficient_basis": sum(
            not row["sufficient_basis_reported"]
            and first_coverage[key]["sufficient_basis_reported"]
            for key, row in last_coverage.items()
        ),
        "persistent_material_prerequisites_reported": len(earlier_material & later_material),
        "new_material_prerequisites_reported": len(later_material - earlier_material),
        "no_longer_reported_prerequisites_not_proven_closed": len(
            earlier_material - later_material
        ),
        "earlier_slots": earlier["slot_progress"],
        "later_slots": later["slot_progress"],
        "earlier_execution_settings": earlier["execution_settings"],
        "later_execution_settings": later["execution_settings"],
        "added_attempt_usage": usage,
        "previous_attempts_changed_or_missing": previous_changed,
        "independent_advancement": independent,
        "qualification": "No automatic closure, stop, semantic equivalence or empirical uplift claim.",
    }
