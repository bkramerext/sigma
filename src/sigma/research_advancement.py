"""Private, passive comparison of actual saved research checkpoints.

No result here authorizes dispatch, closes an obligation, or establishes truth.
An earlier checkpoint must have been captured, not reconstructed from a final
session whose historical artifacts and settlement records may have changed.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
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
        raise TypeError("Missing saved checkpoint timestamp")
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("Checkpoint timestamp lacks time zone")
    return result


def _objective_coverage(
    record: dict[str, Any],
    entries: Sequence[research_continuity.Entry],
    explicit_changes: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    desired = record.get("desired_outcomes")
    if not isinstance(desired, str) or not desired.strip():
        return {"status": "unavailable", "requirements": []}
    # Literal lines are display aids, not a newly invented scientific checklist.
    requirements = {line for line in desired.splitlines() if line.strip()}
    reported: set[str] = set()
    historical_sufficient: set[str] = set()
    latest: dict[tuple[str, str], str] = {}
    unmatched: set[str] = set()
    whole_text_reported = False
    coverage = research_continuity.desired_outcome_coverage(
        entries, [record], explicit_changes=explicit_changes
    )
    reports = {
        row["source"]["artifact_id"]: row for version in coverage for row in version["reports"]
    }
    for _, artifact, _ in entries:
        review = _object(_object(artifact.get("skeptic_output")).get("scientific_evidence_review"))
        raw = review.get("objective_requirements", [])
        if not isinstance(raw, list):
            continue
        exact = {item for item in raw if isinstance(item, str) and item.strip()}
        matches = requirements & exact
        unmatched.update(exact - requirements - {desired})
        if not str(review.get("rationale") or "").strip():
            continue
        whole_text_reported |= desired in exact
        reported.update(matches)
        native = reports.get(artifact["id"], {})
        sufficient = review.get("sufficiency") == "sufficient_for_scoped_claim"
        if sufficient:
            historical_sufficient.update(matches)
        blocked = bool(_object(artifact.get("objective_review")).get("blocking_reasons"))
        if (
            sufficient
            and native.get("basis_state") == "basis_supplied_not_independently_inspected"
            and native.get("basis_current_applicability") == "unassessed"
            and not blocked
            and not artifact.get("retracted_by_artifact_ids")
            and not _object(artifact.get("skeptic_output")).get("objective_retracted")
        ):
            state = "supported_report"
        elif sufficient:
            state = "basis_or_applicability_unknown"
        else:
            state = "insufficient_or_unassessed"
        for item in matches:
            latest[artifact["strategy_id"], item] = state
    current: dict[str, set[str]] = {}
    for (_, requirement), state in latest.items():
        current.setdefault(requirement, set()).add(state)
    return {
        "status": "recorded_not_independently_verified",
        "requirements": [
            {
                "requirement_sha256": _id(item),
                "assessment_reported": item in reported,
                "historical_sufficiency_reported": item in historical_sufficient,
                "latest_assessment_states": sorted(current.get(item, set())),
                "sufficient_basis_reported": current.get(item) == {"supported_report"},
            }
            for item in sorted(requirements)
        ],
        "whole_desired_text_assessment_reported": whole_text_reported,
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
        and session_observability.inventory_complete(record, native, gap, include_auxiliary=True)
        and sum(row.get("attempt_status") != "not_dispatched" for row in native) == len(attempts)
    )
    return attempts, complete


def _attention_audit(
    record: dict[str, Any],
    expanded_steps: list[dict[str, Any]],
    *,
    identity_state: bytes | None,
) -> dict[str, Any]:
    """Intersect exact omitted pointers with current saved ledger prerequisites.

    A later ledger does not prove the prerequisite's status at an older
    dispatch. Aliases remain the existing ledger's decisions, not our own.
    """
    from sigma import research_metrics, research_sessions
    from sigma.obligation_lifecycle import OPEN_STATES
    from sigma.research_obligation_attention import prerequisite_ids

    ledger = research_sessions.obligation_ledger_view(
        record["artifacts"],
        accepted_steps=record["steps"],
        identity_state=identity_state,
    )
    rows = ledger["obligations"]
    if len(rows) > MAX_ROWS * 8:
        return {"status": "unavailable", "reason": "ledger_size_limit"}
    by_id = {row["obligation_id"]: row for row in rows}
    aliases: dict[str, set[str]] = {}
    for key, row in by_id.items():
        for alias in row.get("alias_ids", []):
            aliases.setdefault(alias, set()).add(key)
    required = prerequisite_ids(rows)
    unresolved = {key for key, row in by_id.items() if row.get("status") in OPEN_STATES}
    known = 0
    missing = 0
    possible = set()
    unmapped = set()
    eligible = [
        step
        for step in session_observability.unique_rows(record["steps"])
        if step.get("role") in ("investigator", "skeptic")
        and step.get("attempt_status") != "not_dispatched"
    ]
    expanded = {step.get("id"): step for step in expanded_steps if step.get("id")}
    dispositions: Counter[str] = Counter()
    for saved in eligible:
        step = expanded.get(saved.get("id"))
        if saved.get("observability_conflict"):
            dispositions["unverified_or_corrupt"] += 1
            continue
        if step is None:
            kind = "unverified_or_unexpanded" if saved.get("provider_input_audit") else "absent"
            dispositions[kind] += 1
            continue
        audit = _object(step.get("provider_input_audit"))
        body = audit.get("request_body")
        if (
            not isinstance(body, dict)
            or session_observability.receipt_state(step) != "confirmed"
            or session_observability.audit_receipt_basis(step) != "verified_body"
            or hashlib.sha256(research_metrics._json(body).encode()).hexdigest()
            != audit.get("request_body_sha256")
            or research_metrics._wire_bytes(body) != audit.get("request_body_bytes")
        ):
            dispositions["unverified_or_corrupt"] += 1
            continue
        context = research_metrics._context_from_body(body)
        if context is None:
            dispositions["omission_inventory_unknown"] += 1
            continue
        pointers = context.get("obligation_ledger_omitted_ids")
        count = context.get("obligation_ledger_omitted_count")
        if (
            not isinstance(pointers, list)
            or type(count) is not int
            or count < len(pointers)
            or any(not isinstance(pointer, str) for pointer in pointers)
            or len(set(pointers)) != len(pointers)
        ):
            dispositions["omission_inventory_unknown"] += 1
            continue
        known += 1
        dispositions["bounded" if count > len(pointers) else "complete"] += 1
        missing += count - len(pointers)
        for pointer in pointers:
            candidates = aliases.get(pointer, set()) | ({pointer} if pointer in by_id else set())
            if len(candidates) != 1:
                unmapped.add(_id(pointer))
                continue
            key = next(iter(candidates))
            if key in required and key in unresolved:
                possible.add(_id(key))
    return {
        "status": "partial_current_checkpoint_audit",
        "frozen_identity_available": identity_state is not None,
        "current_session_ledger_counts": ledger["counts"],
        "current_open_prerequisites": len(required & unresolved),
        "current_open_prerequisite_sha256": (
            sorted(_id(key) for key in required & unresolved)
            if identity_state is not None
            else None
        ),
        "eligible_saved_role_attempts": len(eligible),
        "wire_dispositions": dict(dispositions),
        "role_attempts_without_omission_inventory": len(eligible) - known,
        "alias_history_complete": ledger["alias_history_complete"],
        "recorded_alias_groups": sum(bool(row.get("alias_ids")) for row in rows),
        "exact_wires_with_omission_inventory": known,
        "omitted_pointers_not_retained": missing,
        "unmapped_distinct_omitted_pointers": len(unmapped),
        "possible_current_prerequisite_omission_sha256": sorted(possible),
        "qualification": (
            "Current session ledger only; an intersection warrants investigation, "
            "not a finding about historical dispatch status or semantic equivalence."
        ),
    }


def checkpoint(
    record: dict[str, Any],
    economics: dict[str, Any],
    *,
    expanded_steps: list[dict[str, Any]] | None = None,
    identity_state: bytes | None = None,
) -> dict[str, Any]:
    """Project a captured record and its native economics; aggregate only."""
    from sigma import research_slot_progress, research_state
    from sigma.projects import ProjectError

    try:
        project, session = _id(record.get("project_id")), _id(record.get("id"))
        saved_at = _time(record.get("updated_at")).isoformat()
        artifacts = _rows(record.get("artifacts"))
        _rows(record.get("steps"))
        if len(json.dumps(record, ensure_ascii=False).encode()) > MAX_CHECKPOINT_BYTES:
            raise ValueError("Checkpoint exceeds comparison size limit")
        ids = {_id(row.get("id")) for row in artifacts}
        if len(ids) != len(artifacts) or any(
            row.get("project_id") != record["project_id"]
            or row.get("session_id") != record["id"]
            or not isinstance(row.get("strategy_id"), str)
            or type(row.get("sequence")) is not int
            for row in artifacts
        ):
            raise ValueError("Conflicting or incomplete artifact identity")
        if len({row["sequence"] for row in artifacts}) != len(artifacts):
            raise ValueError("Ambiguous artifact sequence")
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
        changes = research_continuity.recorded_changes(entries, explicit_changes=explicit_changes)
        kinds = {row["source"]["artifact_id"]: row["kind"] for row in changes}
        findings = [
            {
                "finding_sha256": _id(row["id"]),
                "content_sha256": rq_benchmarks.freeze(row),
                "substantive_sha256": rq_benchmarks.freeze(
                    {
                        "signature": research_continuity._signature(row),
                        "withdrawals": row.get("retracted_by_artifact_ids"),
                        "relations": row.get("finding_relations"),
                        "coordinator_negative_result": (
                            row.get("coordinator_decision") == "stop_decisive_counterexample"
                        ),
                    }
                ),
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
        material: set[str] = set()
        for row in latest.values():
            impacts = _object(row.get("scientific_objective_review")).get("obligation_impacts", [])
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
        settings = session_observability.execution_settings(record)
        if "output_token_limit" in settings:
            limit = settings.pop("output_token_limit")
            settings["output_limit_tokens"] = limit if type(limit) is int and limit >= 0 else None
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
            "objective_coverage": _objective_coverage(record, entries, explicit_changes),
            "findings": findings,
            "material_prerequisites_reported": sorted(material),
            "recorded_blocker_count": len(research_continuity.recorded_blockers(record, entries)),
            "material_prerequisites_scope": "latest_saved_strategy_reviews_not_complete_ledger",
            "attention_audit": _attention_audit(
                record, expanded_steps or [], identity_state=identity_state
            ),
            "attempts": attempts,
            "attempt_inventory_complete": complete,
            "slot_progress": research_slot_progress.project(record),
            "execution_settings": settings,
            "independent_advancement": None,
        }
    except (ProjectError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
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
    before = {row["finding_sha256"]: row for row in _rows(earlier["findings"])}
    after = {row["finding_sha256"]: row for row in _rows(later["findings"])}
    if (
        len(before) != len(earlier["findings"])
        or len(after) != len(later["findings"])
        or not before.keys() <= after.keys()
    ):
        raise ValueError("Finding inventory is not longitudinally comparable")
    new = [row for row in later["findings"] if row["finding_sha256"] not in before]
    revised = {
        key: row
        for key, row in before.items()
        if row["content_sha256"] != after[key]["content_sha256"]
    }
    substantive_revised = {
        key
        for key, row in revised.items()
        if row["substantive_sha256"] != after[key]["substantive_sha256"]
    }
    new_negative_ids = {row["finding_sha256"] for row in new if row["negative_result_reported"]}
    revised_negative_ids = {
        key for key in substantive_revised if after[key]["negative_result_reported"]
    }
    previous_attempts = {row["attempt_sha256"]: row for row in _rows(earlier["attempts"])}
    current_attempts = {row["attempt_sha256"]: row for row in _rows(later["attempts"])}
    added = [row for key, row in current_attempts.items() if key not in previous_attempts]
    previous_changed = sum(
        current_attempts.get(key) != row for key, row in previous_attempts.items()
    )
    complete = (
        len(previous_attempts) == len(earlier["attempts"])
        and len(current_attempts) == len(later["attempts"])
        and earlier.get("attempt_inventory_complete") is True
        and later.get("attempt_inventory_complete") is True
        and not previous_changed
    )
    usage = _summary(
        [{**row, "cached_input_tokens": None, "reasoning_tokens": None} for row in added],
        complete=complete,
    )
    first_coverage = {
        row["requirement_sha256"]: row for row in earlier["objective_coverage"]["requirements"]
    }
    last_coverage = {
        row["requirement_sha256"]: row for row in later["objective_coverage"]["requirements"]
    }
    if first_coverage.keys() != last_coverage.keys():
        raise ValueError("Objective requirement projection changed")
    earlier_material = set(earlier["material_prerequisites_reported"])
    later_material = set(later["material_prerequisites_reported"])
    first_open = earlier["attention_audit"].get("current_open_prerequisite_sha256")
    last_open = later["attention_audit"].get("current_open_prerequisite_sha256")
    ledger_delta = None
    if isinstance(first_open, list) and isinstance(last_open, list):
        first_ids, last_ids = set(first_open), set(last_open)
        ledger_delta = {
            "persistent": len(first_ids & last_ids),
            "new": len(last_ids - first_ids),
            "no_longer_open_or_present_not_proven_closed": len(first_ids - last_ids),
        }
    independent = None
    if independent_observation is not None:
        verified = rq_benchmarks.validated_observation(independent_observation)
        if (
            verified is None
            or verified["reviewed_output_sha256"] != later["reviewed_output_sha256"]
        ):
            raise ValueError("Independent review does not bind to the later saved output")
        new_ids = {row["finding_sha256"] for row in new}
        bound_findings = {
            _id(key): digest for key, digest in verified["output"]["finding_digests"].items()
        }
        if bound_findings != {key: row["content_sha256"] for key, row in after.items()}:
            raise ValueError("Checkpoint finding inventory differs from reviewed output")
        candidate_ids = new_ids | set(revised)
        selected = []
        for row in verified["evaluation"]["evidence"]:
            key = _id(row["finding_id"])
            if (
                key in new_ids
                or key in revised
                and (
                    row.get("earlier_content_sha256") == before[key]["content_sha256"]
                    and row.get("later_content_sha256") == after[key]["content_sha256"]
                    and (
                        row["kind"] in ("administrative", "repetition", "unknown")
                        or (
                            key in substantive_revised
                            and row["kind"] in ("refinement", "correction")
                        )
                    )
                )
            ):
                selected.append(row)
        observed = {_id(row["finding_id"]) for row in selected}
        input_total = usage["input_tokens"]["total"]
        output_total = usage["output_tokens"]["total"]
        evaluation = rq_benchmarks.evaluate(
            selected,
            finding_ids={
                value for value in verified["output"]["finding_ids"] if _id(value) in candidate_ids
            },
            evidence_ids=set(verified["output"]["evidence_ids"]),
            total_tokens=(
                input_total + output_total
                if type(input_total) is int and type(output_total) is int
                else None
            ),
        )
        supported_ids = {
            _id(row["finding_id"])
            for row in selected
            if row["kind"] in ("new", "refinement", "correction")
            and row["rigor"] == "supported"
            and row["importance"] == "material"
            and row["alignment"] == "objective"
        }
        independent = {
            "assessed": len(observed),
            "supported_material_negative_results": len(
                supported_ids & (new_negative_ids | revised_negative_ids)
            ),
            "supported_material_new_id_negatives": len(supported_ids & new_negative_ids),
            "supported_material_revised_id_negatives": len(supported_ids & revised_negative_ids),
            "unassessed": len(candidate_ids - observed),
            "revised_findings_assessed": len(observed & set(revised)),
            "material_supported_contributions": evaluation[
                "material_supported_objective_contributions"
            ],
            "contribution_kinds": evaluation["material_supported_contribution_kinds"],
            "reviewed_change_kinds": evaluation["dimensions"]["kind"],
            "contributions_per_100k_tokens": evaluation["contributions_per_100k_tokens"],
            "qualification": "Explicit independent reviewer attestation, not proof or authentication.",
        }
    return {
        "status": "recorded_checkpoint_comparison",
        "earlier_saved_at": earlier["saved_at"],
        "later_saved_at": later["saved_at"],
        "new_findings": len(new),
        "earlier_finding_records_revised": len(revised),
        "substantive_revisions_recorded": len(substantive_revised),
        "revision_bindings": [
            {
                "finding_sha256": key,
                "earlier_content_sha256": row["content_sha256"],
                "later_content_sha256": after[key]["content_sha256"],
            }
            for key, row in sorted(revised.items())
        ],
        "recorded_change_kinds": dict(Counter(row["kind"] for row in new)),
        "negative_results_reported": len(new_negative_ids),
        "revised_negative_results_reported": len(revised_negative_ids),
        "revised_findings_newly_reporting_negative_result": sum(
            not before[key]["negative_result_reported"] for key in revised_negative_ids
        ),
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
        "earlier_recorded_blocker_count": earlier["recorded_blocker_count"],
        "later_recorded_blocker_count": later["recorded_blocker_count"],
        "ledger_open_prerequisite_delta": ledger_delta,
        "earlier_attention_audit": earlier["attention_audit"],
        "later_attention_audit": later["attention_audit"],
        "earlier_slots": earlier["slot_progress"],
        "later_slots": later["slot_progress"],
        "earlier_execution_settings": earlier["execution_settings"],
        "later_execution_settings": later["execution_settings"],
        "added_attempt_usage": usage,
        "previous_attempts_changed_or_missing": previous_changed,
        "independent_advancement": independent,
        "qualification": "No automatic closure, stop, semantic equivalence or empirical uplift claim.",
    }
